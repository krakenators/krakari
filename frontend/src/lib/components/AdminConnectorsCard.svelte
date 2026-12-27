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

	interface ConnectorPolicy {
		scope: string;
		label: string;
		sync_enabled: boolean;
		sync_mode: 'label_and_review' | 'label_and_auto' | 'label_only';
		gmail_label: string;
		gmail_query: string;
		default_visibility: string;
		sync_attachments: boolean;
		drop_promotions: boolean;
		max_daily_ingests: number;
		poll_interval_minutes: number;
	}

	interface AdminConnectorRow {
		id: string | null;
		username: string;
		provider: string;
		scope: string;
		label: string | null;
		status: string;
		connected: boolean;
		account_email: string | null;
		account_name: string | null;
		scopes: string[];
		config?: Record<string, unknown>;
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

	let rows = $state<AdminConnectorRow[]>([]);
	let loading = $state(true);
	let busyKey = $state<string | null>(null);
	let connectingShared = $state(false);
	let expandedId = $state<string | null>(null);
	let policyDrafts = $state<Record<string, ConnectorPolicy>>({});
	let newSharedScope = $state('household');
	let newSharedLabel = $state('');
	let toast = $state<string | null>(null);
	let errorMsg = $state<string | null>(null);

	let sharedCircles = $derived(
		appState.availableCircles.filter((c) => c !== 'private' && c !== 'admins')
	);
	let sharedRows = $derived(rows.filter((r) => r.scope && r.scope !== 'personal'));
	let personalRows = $derived(rows.filter((r) => !r.scope || r.scope === 'personal'));

	function flash(msg: string) {
		toast = msg;
		setTimeout(() => {
			if (toast === msg) toast = null;
		}, 4500);
	}

	function fmtSyncMode(mode?: unknown): string {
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

	async function loadAll() {
		loading = true;
		errorMsg = null;
		try {
			const data = await api.listAdminConnectors();
			rows = data;
			const nextDrafts: Record<string, ConnectorPolicy> = {};
			for (const r of data) {
				if (!r.id || r.scope === 'personal') continue;
				const cfg = (r.config || {}) as Record<string, unknown>;
				const rawMode = String(cfg.sync_mode ?? 'label_and_review');
				const mode: ConnectorPolicy['sync_mode'] =
					rawMode === 'label_and_auto' || rawMode === 'label_only' ? rawMode : 'label_and_review';
				nextDrafts[r.id] = {
					scope: r.scope || 'household',
					label: r.label || '',
					sync_enabled: Boolean(cfg.sync_enabled),
					sync_mode: mode,
					gmail_label: String(cfg.gmail_label ?? 'Krakari'),
					gmail_query: String(cfg.gmail_query ?? ''),
					default_visibility: String(cfg.default_visibility ?? r.scope ?? 'household'),
					sync_attachments: cfg.sync_attachments !== false,
					drop_promotions: cfg.drop_promotions !== false,
					max_daily_ingests: Number(cfg.max_daily_ingests ?? 50),
					poll_interval_minutes: Number(cfg.poll_interval_minutes ?? 15)
				};
			}
			policyDrafts = nextDrafts;
		} catch (err) {
			errorMsg = err instanceof Error ? err.message : 'Failed to load household connections';
		} finally {
			loading = false;
		}
	}

	async function handleConnectShared(e: Event) {
		e.preventDefault();
		if (connectingShared) return;
		connectingShared = true;
		errorMsg = null;
		try {
			const res = await api.getAdminSharedConnectorAuthorizeUrl('google', {
				scope: newSharedScope,
				label: newSharedLabel.trim() || undefined
			});
			if (res.authorize_url) {
				window.location.href = res.authorize_url;
				return;
			}
		} catch (err) {
			errorMsg = err instanceof Error ? err.message : 'Unable to start shared Google connection';
		} finally {
			connectingShared = false;
		}
	}

	async function handleSaveSharedPolicy(id: string) {
		const draft = policyDrafts[id];
		if (!draft) return;
		busyKey = id;
		errorMsg = null;
		try {
			await api.updateAdminConnectorConfigById(id, {
				scope: draft.scope,
				label: draft.label,
				sync_enabled: draft.sync_enabled,
				sync_mode: draft.sync_mode,
				gmail_label: draft.gmail_label,
				gmail_query: draft.gmail_query,
				default_visibility: draft.default_visibility,
				sync_attachments: draft.sync_attachments,
				drop_promotions: draft.drop_promotions,
				max_daily_ingests: draft.max_daily_ingests,
				poll_interval_minutes: draft.poll_interval_minutes
			});
			flash('Saved shared account policy');
			expandedId = null;
			await loadAll();
		} catch (err) {
			errorMsg = err instanceof Error ? err.message : 'Failed to save shared account policy';
		} finally {
			busyKey = null;
		}
	}

	async function handleSyncShared(row: AdminConnectorRow) {
		if (!row.id) return;
		busyKey = row.id;
		errorMsg = null;
		try {
			const res = await api.syncAdminConnectorNowById(row.id);
			if (res.ok) {
				if (res.initialized) {
					flash(res.message || 'Initialized shared Gmail sync cursor');
				} else if (res.skipped === 'label_not_found') {
					errorMsg = res.message || 'Configured Gmail label was not found.';
				} else {
					const parts = [`${res.ingested ?? 0} saved`];
					if (res.suggested) parts.push(`${res.suggested} for review`);
					parts.push(`${res.skipped ?? 0} filtered`);
					flash(`Synced ${row.account_email || 'shared inbox'}: ${parts.join(', ')}`);
				}
				await loadAll();
			} else {
				errorMsg = res.error || 'Shared sync failed';
			}
		} catch (err) {
			errorMsg = err instanceof Error ? err.message : 'Shared sync failed';
		} finally {
			busyKey = null;
		}
	}

	async function handleTest(row: AdminConnectorRow) {
		const key = row.id || `${row.username}:${row.provider}`;
		busyKey = key;
		errorMsg = null;
		try {
			const res = row.id
				? await api.testAdminConnectorById(row.id)
				: await api.testAdminConnector(row.username, row.provider);
			if (res.ok) {
				flash(`${row.label || row.account_email || row.username} (${row.provider}): OK — ${res.calendar_summary || res.account_email || 'healthy'}`);
			} else {
				errorMsg = `${row.label || row.username} (${row.provider}): ${res.error || 'health check failed'}`;
			}
		} catch (err) {
			errorMsg = err instanceof Error ? err.message : 'Health check failed';
		} finally {
			busyKey = null;
		}
	}

	async function handleDisconnect(row: AdminConnectorRow) {
		const key = row.id || `${row.username}:${row.provider}`;
		busyKey = key;
		errorMsg = null;
		try {
			if (row.id) {
				await api.disconnectAdminConnectorById(row.id);
			} else {
				await api.disconnectAdminConnector(row.username, row.provider);
			}
			flash(`Disconnected ${row.label || row.account_email || row.username}'s ${row.provider} connector`);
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

	$effect(() => {
		if (!browser) return;
		const provider = page.url.searchParams.get('connector');
		const status = page.url.searchParams.get('status');
		const detail = page.url.searchParams.get('detail');
		if (!provider || !status) return;
		if (status === 'connected') {
			flash(`Connected shared ${provider.charAt(0).toUpperCase() + provider.slice(1)} account!`);
			loadAll();
		} else if (status === 'error') {
			errorMsg = `Could not connect shared ${provider} account: ${detail || 'OAuth error'}`;
		}
		window.history.replaceState({}, '', `${window.location.pathname}`);
	});
</script>

<section class="space-y-4 rounded-2xl border border-stone-200/80 bg-white p-4 shadow-2xs dark:border-stone-800 dark:bg-[#1d1d1b]">
	<div class="flex flex-wrap items-center justify-between gap-2">
		<div>
			<div class="flex items-center gap-2">
				<Users class="h-4 w-4 text-amber-600 dark:text-amber-400" />
				<h2 class="text-sm font-semibold text-stone-900 dark:text-stone-100">
					Shared Household Accounts (Calendar &amp; Gmail)
				</h2>
			</div>
			<p class="mt-0.5 text-xs text-stone-500 dark:text-stone-400">
				Connect a shared family Google account once and choose which circle can see its live Calendar in Today's Briefing, search its Gmail in chat, and receive auto-synced records.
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

	<!-- Connect a Shared Google Account -->
	<form
		onsubmit={handleConnectShared}
		class="flex flex-wrap items-end gap-2 rounded-xl border border-amber-200/70 bg-amber-50/40 p-3 dark:border-amber-500/25 dark:bg-amber-950/15"
	>
		<label class="min-w-44 flex-1 space-y-1">
			<span class="text-[11px] font-medium text-stone-700 dark:text-stone-300">Account Label (optional)</span>
			<input
				type="text"
				bind:value={newSharedLabel}
				maxlength="80"
				placeholder="e.g. Family Shared Email"
				class="w-full rounded-lg border border-stone-200 bg-white px-2.5 py-1.5 text-xs text-stone-900 outline-none focus:border-amber-500 dark:border-stone-700 dark:bg-stone-900 dark:text-stone-100"
			/>
		</label>
		<label class="w-40 space-y-1">
			<span class="text-[11px] font-medium text-stone-700 dark:text-stone-300">Visible to Circle</span>
			<select
				bind:value={newSharedScope}
				class="w-full rounded-lg border border-stone-200 bg-white px-2.5 py-1.5 text-xs capitalize text-stone-900 outline-none focus:border-amber-500 dark:border-stone-700 dark:bg-stone-900 dark:text-stone-100"
			>
				{#each sharedCircles as circle (circle)}
					<option value={circle}>{circle}</option>
				{/each}
			</select>
		</label>
		<button
			type="submit"
			disabled={connectingShared}
			class="inline-flex items-center gap-1.5 rounded-lg bg-stone-900 px-3 py-1.5 text-xs font-medium text-white transition hover:bg-stone-800 disabled:opacity-50 dark:bg-amber-500 dark:text-stone-950 dark:hover:bg-amber-400"
		>
			{#if connectingShared}
				<Loader2 class="h-3.5 w-3.5 animate-spin" />
			{:else}
				<ExternalLink class="h-3.5 w-3.5" />
			{/if}
			<span>Connect Shared Google Account</span>
		</button>
	</form>

	{#if loading}
		<div class="h-16 animate-pulse rounded-xl bg-stone-100 dark:bg-stone-800/60"></div>
	{:else}
		{#if sharedRows.length > 0}
			<div class="space-y-2.5">
				{#each sharedRows as row (row.id || `${row.provider}:${row.account_email}`)}
					{@const rowKey = row.id || `${row.username}:${row.provider}`}
					{@const draft = row.id ? policyDrafts[row.id] : null}
					<div class="rounded-xl border border-emerald-200/70 bg-emerald-50/30 p-3 dark:border-emerald-500/25 dark:bg-emerald-950/15">
						<div class="flex flex-wrap items-center justify-between gap-2">
							<div class="min-w-56 flex-1 space-y-0.5">
								<div class="flex flex-wrap items-center gap-1.5">
									<span class="text-sm font-semibold text-stone-900 dark:text-stone-100">
										{row.label || row.account_email || 'Shared Google Account'}
									</span>
									<span class="rounded-full bg-amber-100 px-2 py-0.5 text-[10px] font-semibold capitalize text-amber-900 dark:bg-amber-500/20 dark:text-amber-300">
										Shared · {row.scope}
									</span>
									<span class="rounded-full px-2 py-0.5 text-[10px] font-semibold {row.connected
										? 'bg-emerald-100 text-emerald-800 dark:bg-emerald-500/20 dark:text-emerald-300'
										: 'bg-amber-100 text-amber-900 dark:bg-amber-500/20 dark:text-amber-300'}">
										{row.status}
									</span>
									{#if row.connected && !row.config?.sync_enabled}
										<span class="rounded-full bg-stone-200/80 px-2 py-0.5 text-[10px] font-medium text-stone-600 dark:bg-stone-800 dark:text-stone-400">
											Auto-sync off
										</span>
									{:else if row.connected}
										<span class="rounded-full bg-amber-100/90 px-2 py-0.5 text-[10px] font-medium text-amber-900 dark:bg-amber-500/20 dark:text-amber-300">
											{fmtSyncMode(row.config?.sync_mode)}
										</span>
									{/if}
								</div>
								<p class="text-[11px] text-stone-500 dark:text-stone-400">
									{row.account_email || 'No email'} · Connected by {row.username}
									{#if row.sync_cursor?.last_synced_at}
										· Last sync: {fmtTime(row.sync_cursor.last_synced_at)}
									{/if}
									{#if row.sync_cursor?.last_error}
										· <span class="text-amber-700 dark:text-amber-400">{row.sync_cursor.last_error}</span>
									{/if}
								</p>
							</div>
							<div class="flex flex-wrap items-center gap-1.5">
								{#if row.id}
									<button
										type="button"
										onclick={() => (expandedId = expandedId === row.id ? null : row.id)}
										class="inline-flex items-center gap-1 rounded-lg border border-stone-200 bg-white px-2.5 py-1 text-[11px] font-medium text-stone-700 hover:bg-stone-100 dark:border-stone-700 dark:bg-stone-900 dark:text-stone-200"
									>
										<SlidersHorizontal class="h-3 w-3" />
										<span>Policy</span>
									</button>
									<button
										type="button"
										disabled={busyKey === rowKey}
										onclick={() => handleSyncShared(row)}
										class="inline-flex items-center gap-1 rounded-lg border border-stone-200 bg-white px-2.5 py-1 text-[11px] font-medium text-stone-700 hover:bg-stone-100 disabled:opacity-60 dark:border-stone-700 dark:bg-stone-900 dark:text-stone-200"
									>
										{#if busyKey === rowKey}
											<Loader2 class="h-3 w-3 animate-spin" />
										{:else}
											<RefreshCw class="h-3 w-3" />
										{/if}
										<span>Sync Now</span>
									</button>
								{/if}
								<button
									type="button"
									disabled={busyKey === rowKey}
									onclick={() => handleTest(row)}
									class="inline-flex items-center gap-1 rounded-lg border border-stone-200 bg-white px-2.5 py-1 text-[11px] font-medium text-stone-700 hover:bg-stone-100 disabled:opacity-60 dark:border-stone-700 dark:bg-stone-900 dark:text-stone-200"
								>
									<ShieldCheck class="h-3 w-3" />
									<span>Test</span>
								</button>
								<button
									type="button"
									disabled={busyKey === rowKey}
									onclick={() => handleDisconnect(row)}
									class="inline-flex items-center gap-1 rounded-lg border border-red-200 bg-white px-2.5 py-1 text-[11px] font-medium text-red-700 hover:bg-red-50 disabled:opacity-60 dark:border-red-900/50 dark:bg-stone-900 dark:text-red-400"
								>
									<Unplug class="h-3 w-3" />
									<span>Disconnect</span>
								</button>
							</div>
						</div>

						{#if row.id && expandedId === row.id && draft}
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
									<span class="text-[11px] font-medium text-stone-600 dark:text-stone-400">Account Label</span>
									<input
										type="text"
										bind:value={draft.label}
										maxlength="80"
										placeholder="Family Shared Email"
										class="w-full rounded-lg border border-stone-200 bg-white px-2.5 py-1.5 text-xs dark:border-stone-700 dark:bg-stone-950 dark:text-stone-100"
									/>
								</label>
								<label class="block space-y-1">
									<span class="text-[11px] font-medium text-stone-600 dark:text-stone-400">Visible to Circle (Calendar &amp; Chat Tools)</span>
									<select
										bind:value={draft.scope}
										class="w-full rounded-lg border border-stone-200 bg-white px-2.5 py-1.5 text-xs capitalize dark:border-stone-700 dark:bg-stone-950 dark:text-stone-100"
									>
										{#each sharedCircles as circle (circle)}
											<option value={circle}>{circle}</option>
										{/each}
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
									<span class="text-[11px] font-medium text-stone-600 dark:text-stone-400">Default Synced Record Visibility</span>
									<select
										bind:value={draft.default_visibility}
										class="w-full rounded-lg border border-stone-200 bg-white px-2.5 py-1.5 text-xs capitalize dark:border-stone-700 dark:bg-stone-950 dark:text-stone-100"
									>
										{#each sharedCircles as circle (circle)}
											<option value={circle}>{circle}</option>
										{/each}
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
										disabled={busyKey === rowKey}
										onclick={() => row.id && handleSaveSharedPolicy(row.id)}
										class="inline-flex items-center gap-1.5 rounded-lg bg-amber-600 px-3 py-1.5 text-xs font-semibold text-white transition hover:bg-amber-700 disabled:opacity-60"
									>
										<Save class="h-3.5 w-3.5" />
										<span>Save Policy</span>
									</button>
								</div>
							</div>
						{/if}
					</div>
				{/each}
			</div>
		{:else}
			<p class="text-xs text-stone-500 dark:text-stone-400">
				No shared household accounts connected yet. Use the form above to link a shared family Gmail &amp; Calendar.
			</p>
		{/if}

		<!-- Member Personal Accounts (Metadata Health) -->
		<div class="space-y-2 border-t border-stone-200/80 pt-3 dark:border-stone-800">
			<div class="flex items-center gap-1.5">
				<Link2 class="h-3.5 w-3.5 text-stone-500 dark:text-stone-400" />
				<h3 class="text-xs font-semibold uppercase tracking-wide text-stone-600 dark:text-stone-300">
					Member Personal Accounts (Metadata Health)
				</h3>
			</div>
			<p class="text-[11px] text-stone-500 dark:text-stone-400">
				Shows connection status &amp; health checks across personal member accounts. Personal OAuth tokens and email contents remain strictly private to each member.
			</p>
			{#if personalRows.length === 0}
				<p class="text-xs text-stone-500 dark:text-stone-400">
					No personal member accounts connected yet.
				</p>
			{:else}
				<div class="space-y-2">
					{#each personalRows as row (row.id || `${row.username}:${row.provider}`)}
						{@const key = row.id || `${row.username}:${row.provider}`}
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
		</div>
	{/if}
</section>
