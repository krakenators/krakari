<script lang="ts">
	import { Check, ChevronDown, ChevronUp, Loader2, PlugZap, Plus, RefreshCw, Settings, Shield, Trash2, Users, X } from 'lucide-svelte';
	import { api } from '$lib/api/client';
	import AIProviderSettingsCard from '$lib/components/AIProviderSettingsCard.svelte';
	import ConnectorsSettingsCard from '$lib/components/ConnectorsSettingsCard.svelte';
	import HouseholdProfileCard from '$lib/components/HouseholdProfileCard.svelte';
	import NotificationSettingsCard from '$lib/components/NotificationSettingsCard.svelte';
	import type { HouseholdConfig, MCPServerStatus } from '$lib/api/types';
	import { appState } from '$lib/stores/user.svelte';

	let config = $state<HouseholdConfig | null>(null);
	let mcpServers = $state<MCPServerStatus[]>([]);
	let loadingMcp = $state(false);
	let testingServer = $state<string | null>(null);
	let expandedServer = $state<string | null>(null);
	let loading = $state(true);
	let toast = $state<string | null>(null);
	let errorMsg = $state<string | null>(null);

	// New member form
	let newUsername = $state('');
	let newDisplayName = $state('');
	let newCircles = $state('household');
	let newIsAdmin = $state(false);

	// New circle form
	let newCircleName = $state('');

	function flash(msg: string) {
		toast = msg;
		setTimeout(() => {
			if (toast === msg) toast = null;
		}, 2800);
	}

	async function loadConfig() {
		loading = true;
		errorMsg = null;
		try {
			config = await api.getHouseholdConfig();
		} catch (err) {
			errorMsg = err instanceof Error ? err.message : 'Failed to load household configuration';
		} finally {
			loading = false;
		}
	}

	async function loadMcpServers(probe = false) {
		loadingMcp = true;
		try {
			mcpServers = await api.listMcpServers(probe);
		} catch (err) {
			console.error('Failed to load MCP servers', err);
		} finally {
			loadingMcp = false;
		}
	}

	async function handleRefreshMcp() {
		loadingMcp = true;
		try {
			mcpServers = await api.refreshMcpServers();
			flash('Refreshed MCP connections');
		} catch (err) {
			errorMsg = err instanceof Error ? err.message : 'Failed to refresh MCP servers';
		} finally {
			loadingMcp = false;
		}
	}

	async function handleTestMcp(serverName: string) {
		testingServer = serverName;
		try {
			const updated = await api.testMcpServer(serverName);
			mcpServers = mcpServers.map((s) => (s.name === serverName ? updated : s));
			flash(
				updated.status === 'connected'
					? `${updated.display_name}: ${updated.tool_count} tools ready`
					: `${updated.display_name}: ${updated.status}`
			);
		} catch (err) {
			errorMsg = err instanceof Error ? err.message : 'MCP connection test failed';
		} finally {
			testingServer = null;
		}
	}

	$effect(() => {
		void appState.currentUser;
		loadConfig();
		loadMcpServers(false);
	});

	async function handleAddMember(e: Event) {
		e.preventDefault();
		if (!newUsername.trim() || !newDisplayName.trim()) return;
		errorMsg = null;
		try {
			const circleList = newCircles
				.split(',')
				.map((s) => s.trim().toLowerCase())
				.filter(Boolean);
			await api.upsertHouseholdMember({
				username: newUsername.trim().toLowerCase(),
				display_name: newDisplayName.trim(),
				circles: circleList,
				is_admin: newIsAdmin,
				active: true
			});
			newUsername = '';
			newDisplayName = '';
			newCircles = 'household';
			newIsAdmin = false;
			flash('Member saved');
			await loadConfig();
		} catch (err) {
			errorMsg = err instanceof Error ? err.message : 'Failed to save member';
		}
	}

	async function toggleMemberCircle(username: string, displayName: string, currentCircles: string[], isAdmin: boolean, circle: string) {
		const has = currentCircles.includes(circle);
		const next = has ? currentCircles.filter((c) => c !== circle) : [...currentCircles, circle];
		try {
			await api.upsertHouseholdMember({
				username,
				display_name: displayName,
				circles: next,
				is_admin: isAdmin,
				active: true
			});
			await loadConfig();
		} catch (err) {
			errorMsg = err instanceof Error ? err.message : 'Failed to update member circles';
		}
	}

	async function removeMember(username: string) {
		try {
			await api.deleteHouseholdMember(username);
			flash(`Removed ${username}`);
			await loadConfig();
		} catch (err) {
			errorMsg = err instanceof Error ? err.message : 'Failed to remove member';
		}
	}

	async function handleAddCircle(e: Event) {
		e.preventDefault();
		if (!config || !newCircleName.trim()) return;
		const slug = newCircleName.trim().toLowerCase().replace(/[^a-z0-9_-]/g, '');
		if (!slug) return;
		try {
			const updated = await api.updateHouseholdConfig({
				circles: Array.from(new Set([...config.circles, slug]))
			});
			config = { ...config, ...updated };
			appState.availableCircles = updated.circles;
			newCircleName = '';
			flash(`Added "${slug}" circle`);
		} catch (err) {
			errorMsg = err instanceof Error ? err.message : 'Failed to add circle';
		}
	}

	async function handleRemoveCircle(circle: string) {
		if (!config || circle === 'household' || circle === 'private') return;
		if (!confirm(`Remove the "${circle}" circle? Members will be unassigned from it and any domain defaulting to it will reset to Household.`)) {
			return;
		}
		errorMsg = null;
		try {
			const nextCircles = config.circles.filter((c) => c !== circle);
			const updated = await api.updateHouseholdConfig({ circles: nextCircles });
			config = { ...config, ...updated };
			appState.availableCircles = updated.circles;
			appState.currentUserCircles = appState.currentUserCircles.filter((c) => c !== circle);
			flash(`Removed "${circle}" circle`);
		} catch (err) {
			errorMsg = err instanceof Error ? err.message : 'Failed to remove circle';
		}
	}

	async function updateDomainDefault(domain: string, defaultVis: string) {
		if (!config) return;
		const policies = {
			...config.domain_policies,
			[domain]: {
				...(config.domain_policies[domain] || { allowed_circles: ['household'] }),
				default_visibility: defaultVis
			}
		};
		try {
			const updated = await api.updateHouseholdConfig({ domain_policies: policies });
			config = { ...config, ...updated };
			flash(`Updated ${domain} default circle to ${defaultVis}`);
		} catch (err) {
			errorMsg = err instanceof Error ? err.message : 'Failed to update domain policy';
		}
	}
</script>

<div class="flex-1 overflow-y-auto px-4 py-6 md:px-8">
	<div class="mx-auto max-w-4xl space-y-6">
		<div>
			<h1 class="flex items-center gap-2 text-2xl font-semibold tracking-tight text-stone-900 dark:text-stone-100">
				<Settings class="h-6 w-6 text-amber-600 dark:text-amber-400" />
				<span>Household &amp; Access Circles</span>
			</h1>
			<p class="mt-0.5 text-sm text-stone-500 dark:text-stone-400">
				Manage members, sharing circles (<code class="text-xs">household</code>, <code class="text-xs">parents</code>, <code class="text-xs">private</code>, or custom groups), and domain defaults.
			</p>
		</div>

		{#if toast}
			<div class="inline-flex items-center gap-1.5 rounded-full bg-emerald-100 px-3 py-1 text-xs font-medium text-emerald-900 dark:bg-emerald-500/20 dark:text-emerald-300">
				<Check class="h-3.5 w-3.5" />
				<span>{toast}</span>
			</div>
		{/if}

		{#if errorMsg}
			<div class="rounded-xl border border-red-200 bg-red-50 px-3.5 py-2.5 text-xs text-red-800 dark:border-red-900/50 dark:bg-red-950/40 dark:text-red-300">
				{errorMsg}
			</div>
		{/if}

		{#if loading && !config}
			<div class="h-40 animate-pulse rounded-2xl bg-stone-200/70 dark:bg-stone-800/70"></div>
		{:else if config}
			<!-- Active User Context -->
			<div class="rounded-2xl border border-stone-200/80 bg-white p-4 shadow-2xs dark:border-stone-800 dark:bg-[#1d1d1b]">
				<p class="text-xs font-semibold tracking-wider text-stone-500 uppercase dark:text-stone-400">
					Your Active Identity
				</p>
				<div class="mt-2 flex flex-wrap items-center gap-2">
					<span class="text-sm font-semibold text-stone-900 dark:text-stone-100">{appState.currentUser}</span>
					{#each appState.currentUserCircles as c (c)}
						<span class="rounded-full bg-amber-100/80 px-2.5 py-0.5 text-xs font-medium capitalize text-amber-900 dark:bg-amber-500/20 dark:text-amber-300">
							{c}
						</span>
					{/each}
				</div>
			</div>

			<!-- Household Members -->
			<section class="space-y-3 rounded-2xl border border-stone-200/80 bg-white p-4 shadow-2xs dark:border-stone-800 dark:bg-[#1d1d1b]">
				<div class="flex items-center gap-2">
					<Users class="h-4 w-4 text-amber-600 dark:text-amber-400" />
					<h2 class="text-sm font-semibold text-stone-900 dark:text-stone-100">Household Members</h2>
				</div>

				<div class="space-y-2">
					{#each config.members as member (member.username)}
						<div class="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-stone-200/70 bg-stone-50/60 px-3 py-2.5 dark:border-stone-800 dark:bg-stone-900/40">
							<div>
								<p class="text-sm font-medium text-stone-900 dark:text-stone-100">
									{member.display_name}
									<span class="ml-1 text-xs font-normal text-stone-500">@{member.username}</span>
									{#if member.is_admin}
										<span class="ml-1.5 rounded-full bg-amber-100 px-2 py-0.5 text-[10px] font-semibold text-amber-900 dark:bg-amber-500/20 dark:text-amber-300">
											Admin
										</span>
									{/if}
								</p>
							</div>
							<div class="flex flex-wrap items-center gap-1.5">
								{#each config.circles.filter((c) => c !== 'private') as c (c)}
									{@const active = member.circles.includes(c)}
									<button
										type="button"
										disabled={!appState.isAdmin || c === 'household'}
										onclick={() => toggleMemberCircle(member.username, member.display_name, member.circles, member.is_admin, c)}
										class="rounded-full border px-2.5 py-0.5 text-[11px] font-medium capitalize transition {active
											? 'border-amber-400 bg-amber-100/90 text-amber-950 dark:border-amber-500/40 dark:bg-amber-500/20 dark:text-amber-200'
											: 'border-stone-200 bg-white text-stone-400 dark:border-stone-700 dark:bg-stone-900'} disabled:opacity-70"
									>
										{c}
									</button>
								{/each}
								{#if appState.isAdmin && member.display_name.toLowerCase() !== appState.currentUser.toLowerCase()}
									<button
										type="button"
										onclick={() => removeMember(member.username)}
										aria-label="Remove member"
										class="ml-1 rounded p-1 text-stone-400 hover:text-red-600"
									>
										<Trash2 class="h-3.5 w-3.5" />
									</button>
								{/if}
							</div>
						</div>
					{/each}
				</div>

				{#if appState.isAdmin}
					<form onsubmit={handleAddMember} class="grid gap-2 border-t border-stone-200/70 pt-3 sm:grid-cols-4 dark:border-stone-800">
						<input
							type="text"
							bind:value={newUsername}
							placeholder="Username (e.g. kiddo)"
							class="rounded-xl border border-stone-200 bg-stone-50 px-3 py-1.5 text-xs dark:border-stone-700 dark:bg-stone-900 dark:text-stone-100"
						/>
						<input
							type="text"
							bind:value={newDisplayName}
							placeholder="Display name"
							class="rounded-xl border border-stone-200 bg-stone-50 px-3 py-1.5 text-xs dark:border-stone-700 dark:bg-stone-900 dark:text-stone-100"
						/>
						<input
							type="text"
							bind:value={newCircles}
							placeholder="Circles (e.g. household, kids)"
							class="rounded-xl border border-stone-200 bg-stone-50 px-3 py-1.5 text-xs dark:border-stone-700 dark:bg-stone-900 dark:text-stone-100"
						/>
						<button
							type="submit"
							class="inline-flex items-center justify-center gap-1 rounded-xl bg-stone-900 px-3 py-1.5 text-xs font-medium text-white dark:bg-amber-600 dark:text-stone-950"
						>
							<Plus class="h-3.5 w-3.5" />
							<span>Add / Update</span>
						</button>
					</form>
				{/if}
			</section>

			<!-- Circles & Domain Defaults -->
			<section class="space-y-3 rounded-2xl border border-stone-200/80 bg-white p-4 shadow-2xs dark:border-stone-800 dark:bg-[#1d1d1b]">
				<div class="flex items-center gap-2">
					<Shield class="h-4 w-4 text-amber-600 dark:text-amber-400" />
					<h2 class="text-sm font-semibold text-stone-900 dark:text-stone-100">Access Circles &amp; Domain Defaults</h2>
				</div>

				<div class="flex flex-wrap items-center gap-1.5">
					{#each config.circles as c (c)}
						<span class="inline-flex items-center gap-1 rounded-full border border-stone-200 bg-stone-50 px-3 py-1 text-xs font-medium capitalize text-stone-700 dark:border-stone-700 dark:bg-stone-900 dark:text-stone-200">
							<span>{c}</span>
							{#if appState.isAdmin && c !== 'household' && c !== 'private'}
								<button
									type="button"
									onclick={() => handleRemoveCircle(c)}
									title={`Remove "${c}" circle`}
									aria-label={`Remove ${c} circle`}
									class="ml-0.5 rounded-full p-0.5 text-stone-400 transition hover:bg-red-100 hover:text-red-700 dark:hover:bg-red-950/60 dark:hover:text-red-300"
								>
									<X class="h-3 w-3" />
								</button>
							{/if}
						</span>
					{/each}
					{#if appState.isAdmin}
						<form onsubmit={handleAddCircle} class="inline-flex items-center gap-1.5">
							<input
								type="text"
								bind:value={newCircleName}
								placeholder="New circle (e.g. kids)…"
								class="w-40 rounded-full border border-stone-200 bg-stone-50 px-3 py-1 text-xs outline-none focus:border-amber-500 dark:border-stone-700 dark:bg-stone-900 dark:text-stone-100"
							/>
							<button
								type="submit"
								class="rounded-full bg-stone-200/90 px-2.5 py-1 text-xs font-medium text-stone-800 hover:bg-stone-300 dark:bg-stone-800 dark:text-stone-200"
							>
								+ Add
							</button>
						</form>
					{/if}
				</div>

				<div class="grid gap-2 pt-2 sm:grid-cols-2">
					{#each Object.entries(config.domain_policies) as [dom, policy] (dom)}
						<div class="flex items-center justify-between rounded-xl border border-stone-200/70 px-3 py-2 dark:border-stone-800">
							<div>
								<p class="text-xs font-semibold capitalize text-stone-800 dark:text-stone-200">{dom}</p>
								<p class="text-[11px] text-stone-500 dark:text-stone-400">
									Default visibility circle
								</p>
							</div>
							<select
								disabled={!appState.isAdmin}
								value={policy.default_visibility}
								onchange={(e) => updateDomainDefault(dom, (e.currentTarget as HTMLSelectElement).value)}
								class="rounded-lg border border-stone-200 bg-stone-50 px-2.5 py-1 text-xs capitalize text-stone-800 disabled:opacity-60 dark:border-stone-700 dark:bg-stone-900 dark:text-stone-200"
							>
								{#each config.circles as c (c)}
									<option value={c}>{c}</option>
								{/each}
							</select>
						</div>
					{/each}
				</div>
			</section>

			<!-- Connected Live Integrations (MCP Servers) -->
			<section class="space-y-3 rounded-2xl border border-stone-200/80 bg-white p-4 shadow-2xs dark:border-stone-800 dark:bg-[#1d1d1b]">
				<div class="flex flex-wrap items-center justify-between gap-2">
					<div class="flex items-center gap-2">
						<PlugZap class="h-4 w-4 text-amber-600 dark:text-amber-400" />
						<div>
							<h2 class="text-sm font-semibold text-stone-900 dark:text-stone-100">
								Live Connections (MCP)
							</h2>
							<p class="text-[11px] text-stone-500 dark:text-stone-400">
								Per-user &amp; household MCP servers (Google Calendar, Gmail, Home Assistant). Mutating actions always require approval.
							</p>
						</div>
					</div>
					<button
						type="button"
						disabled={loadingMcp}
						onclick={handleRefreshMcp}
						class="inline-flex items-center gap-1.5 rounded-full border border-stone-200 bg-stone-50 px-3 py-1 text-xs font-medium text-stone-700 transition hover:bg-stone-100 disabled:opacity-60 dark:border-stone-700 dark:bg-stone-900 dark:text-stone-200 dark:hover:bg-stone-800"
					>
						<RefreshCw class="h-3.5 w-3.5 {loadingMcp ? 'animate-spin' : ''}" />
						<span>Probe All</span>
					</button>
				</div>

				{#if mcpServers.length === 0}
					<div class="rounded-xl border border-dashed border-stone-200/90 bg-stone-50/60 px-3.5 py-3 text-xs text-stone-600 dark:border-stone-800 dark:bg-stone-900/40 dark:text-stone-400">
						<p class="font-medium text-stone-800 dark:text-stone-200">
							MCP client foundation is active — no external servers enabled yet.
						</p>
						<p class="mt-1">
							Add servers declaratively via <code class="rounded bg-stone-200/70 px-1 py-0.5 text-[11px] dark:bg-stone-800">MCP_SERVERS_JSON</code> in <code class="text-[11px]">k3s-homelab</code> (see <code class="text-[11px]">docs/mcp-google-setup.md</code> for Google Calendar &amp; Gmail setup).
						</p>
					</div>
				{:else}
					<div class="space-y-2">
						{#each mcpServers as srv (srv.name)}
							<div class="rounded-xl border border-stone-200/70 bg-stone-50/60 p-3 dark:border-stone-800 dark:bg-stone-900/40">
								<div class="flex flex-wrap items-center justify-between gap-2">
									<div class="min-w-0 space-y-0.5">
										<div class="flex flex-wrap items-center gap-1.5">
											<span class="text-sm font-medium text-stone-900 dark:text-stone-100">
												{srv.display_name}
											</span>
											<span
												class="rounded-full px-2 py-0.5 text-[10px] font-semibold capitalize {srv.status === 'connected'
													? 'bg-emerald-100 text-emerald-900 dark:bg-emerald-500/20 dark:text-emerald-300'
													: srv.status === 'offline' || srv.status === 'error'
														? 'bg-red-100 text-red-800 dark:bg-red-500/20 dark:text-red-300'
														: 'bg-stone-200/80 text-stone-600 dark:bg-stone-800 dark:text-stone-400'}"
											>
												{srv.status}
											</span>
											<span class="rounded-full bg-amber-100/80 px-2 py-0.5 text-[10px] font-medium capitalize text-amber-900 dark:bg-amber-500/20 dark:text-amber-300">
												{srv.scope === 'personal' && srv.owner_user ? `Personal · ${srv.owner_user}` : srv.scope}
											</span>
											{#each srv.capabilities as cap (cap)}
												<span class="rounded-full bg-sky-100/80 px-2 py-0.5 text-[10px] font-medium capitalize text-sky-900 dark:bg-sky-500/20 dark:text-sky-300">
													{cap}
												</span>
											{/each}
										</div>
										<p class="text-[11px] text-stone-500 dark:text-stone-400">
											<code>{srv.name}</code>
											{#if srv.user_email}
												• {srv.user_email}
											{/if}
											{#if srv.tool_count > 0}
												• {srv.read_tool_count} read / {srv.confirm_tool_count} confirm-gated tools
											{/if}
										</p>
										{#if srv.last_error}
											<p class="text-[11px] text-red-700 dark:text-red-400">
												{srv.last_error}
											</p>
										{/if}
									</div>

									<div class="flex items-center gap-1.5">
										{#if srv.tool_count > 0}
											<button
												type="button"
												onclick={() => (expandedServer = expandedServer === srv.name ? null : srv.name)}
												class="inline-flex items-center gap-1 rounded-lg border border-stone-200 bg-white px-2.5 py-1 text-[11px] font-medium text-stone-700 hover:bg-stone-100 dark:border-stone-700 dark:bg-stone-900 dark:text-stone-300"
											>
												<span>Tools ({srv.tool_count})</span>
												{#if expandedServer === srv.name}
													<ChevronUp class="h-3 w-3" />
												{:else}
													<ChevronDown class="h-3 w-3" />
												{/if}
											</button>
										{/if}
										<button
											type="button"
											disabled={testingServer === srv.name}
											onclick={() => handleTestMcp(srv.name)}
											class="inline-flex items-center gap-1 rounded-lg border border-stone-200 bg-white px-2.5 py-1 text-[11px] font-medium text-stone-700 hover:bg-stone-100 disabled:opacity-60 dark:border-stone-700 dark:bg-stone-900 dark:text-stone-300"
										>
											{#if testingServer === srv.name}
												<Loader2 class="h-3 w-3 animate-spin" />
											{:else}
												<RefreshCw class="h-3 w-3" />
											{/if}
											<span>Test</span>
										</button>
									</div>
								</div>

								{#if expandedServer === srv.name && srv.tools.length > 0}
									<div class="mt-2.5 grid gap-1.5 border-t border-stone-200/70 pt-2.5 sm:grid-cols-2 dark:border-stone-800">
										{#each srv.tools as tool (tool.namespaced_name)}
											<div class="flex items-center justify-between gap-2 rounded-lg bg-white/80 px-2.5 py-1.5 text-[11px] dark:bg-stone-950/50">
												<code class="truncate text-stone-800 dark:text-stone-200">{tool.name}</code>
												<span
													class="shrink-0 rounded-full px-1.5 py-0.5 text-[9px] font-semibold uppercase {tool.requires_confirmation
														? 'bg-amber-100 text-amber-900 dark:bg-amber-500/20 dark:text-amber-300'
														: 'bg-emerald-100 text-emerald-800 dark:bg-emerald-500/20 dark:text-emerald-300'}"
												>
													{tool.requires_confirmation ? 'Approve' : 'Read'}
												</span>
											</div>
										{/each}
									</div>
								{/if}
							</div>
						{/each}
					</div>
				{/if}
			</section>
		{/if}

		<!-- Household Profile & Custom AI Instructions -->
		<HouseholdProfileCard />

		<!-- BYO AI Provider & Capability-Driven Model Routing -->
		<AIProviderSettingsCard />

		<!-- Zero-Friction 1-Click OAuth2 Connectors (Google Calendar & Gmail) -->
		<ConnectorsSettingsCard />

		<!-- Per-User Daily Digest, Task Reminders & Push Notification Settings -->
		<NotificationSettingsCard />
	</div>
</div>
