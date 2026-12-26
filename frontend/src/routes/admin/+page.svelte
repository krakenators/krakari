<script lang="ts">
	import { Check, Loader2, Shield, Trash2, Users } from 'lucide-svelte';
	import { api } from '$lib/api/client';
	import AdminConnectorsCard from '$lib/components/AdminConnectorsCard.svelte';
	import AIProviderSettingsCard from '$lib/components/AIProviderSettingsCard.svelte';
	import HouseholdProfileCard from '$lib/components/HouseholdProfileCard.svelte';
	import PIIShieldSettingsCard from '$lib/components/PIIShieldSettingsCard.svelte';
	import type { HouseholdConfig } from '$lib/api/types';
	import { appState } from '$lib/stores/user.svelte';

	let config = $state<HouseholdConfig | null>(null);
	let loading = $state(true);
	let toast = $state<string | null>(null);
	let errorMsg = $state<string | null>(null);

	let newUsername = $state('');
	let newDisplayName = $state('');
	let newCircles = $state('household');
	let newIsAdmin = $state(false);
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

	async function toggleMemberCircle(
		username: string,
		displayName: string,
		currentCircles: string[],
		isAdmin: boolean,
		circle: string
	) {
		if (!appState.isAdmin) return;
		const next = currentCircles.includes(circle)
			? currentCircles.filter((c) => c !== circle)
			: [...currentCircles, circle];
		try {
			await api.upsertHouseholdMember({ username, display_name: displayName, circles: next, is_admin: isAdmin, active: true });
			flash('Member circles updated');
			await loadConfig();
		} catch (err) {
			errorMsg = err instanceof Error ? err.message : 'Failed to update circles';
		}
	}

	async function removeMember(username: string) {
		try {
			await api.deleteHouseholdMember(username);
			flash('Member removed');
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
		const next = Array.from(new Set([...config.circles, slug]));
		try {
			config = await api.updateHouseholdConfig({ circles: next });
			newCircleName = '';
			flash(`Added circle '${slug}'`);
		} catch (err) {
			errorMsg = err instanceof Error ? err.message : 'Failed to add circle';
		}
	}

	$effect(() => {
		void appState.currentUser;
		loadConfig();
	});
</script>

<div class="h-full overflow-y-auto px-4 pt-5 pb-28 sm:px-8 sm:pt-7">
	<div class="mx-auto max-w-4xl space-y-5">
		<div class="flex flex-wrap items-center justify-between gap-2">
			<div>
				<div class="flex items-center gap-2">
					<Shield class="h-5 w-5 text-amber-600 dark:text-amber-400" />
					<h1 class="text-2xl font-semibold tracking-tight text-stone-900 dark:text-stone-50">
						Admin Portal
					</h1>
				</div>
				<p class="mt-0.5 text-sm text-stone-500 dark:text-stone-400">
					Manage household profile, members, circles, connection health, privacy masking, and AI provider routing.
				</p>
			</div>
			{#if toast}
				<span class="inline-flex items-center gap-1 rounded-full bg-emerald-100 px-3 py-1 text-xs font-medium text-emerald-900 dark:bg-emerald-500/20 dark:text-emerald-300">
					<Check class="h-3.5 w-3.5" />
					{toast}
				</span>
			{/if}
		</div>

		{#if !appState.isAdmin}
			<div class="rounded-2xl border border-amber-200 bg-amber-50 p-5 text-sm text-amber-950 dark:border-amber-500/30 dark:bg-amber-950/30 dark:text-amber-200">
				Admin privileges are required to view or modify household administration settings. Visit <a href="/settings" class="underline">User Settings</a> to manage your personal account.
			</div>
		{:else}
			{#if errorMsg}
				<div class="rounded-xl border border-red-200 bg-red-50 px-3.5 py-2.5 text-xs text-red-800 dark:border-red-900/50 dark:bg-red-950/40 dark:text-red-300">
					{errorMsg}
				</div>
			{/if}

			<!-- All Connected Accounts (Metadata-Only Health & Testing) -->
			<AdminConnectorsCard />

			<!-- Household Profile & Custom AI Instructions -->
			<HouseholdProfileCard />

			<!-- Members & Circles -->
			{#if loading && !config}
				<div class="flex h-28 items-center justify-center rounded-2xl border border-stone-200/80 bg-white dark:border-stone-800 dark:bg-[#1d1d1b]">
					<Loader2 class="h-5 w-5 animate-spin text-stone-400" />
				</div>
			{:else if config}
				<section class="space-y-3 rounded-2xl border border-stone-200/80 bg-white p-4 shadow-2xs dark:border-stone-800 dark:bg-[#1d1d1b]">
					<div class="flex items-center gap-2">
						<Users class="h-4 w-4 text-amber-600 dark:text-amber-400" />
						<h2 class="text-sm font-semibold text-stone-900 dark:text-stone-100">Household Members &amp; Circles</h2>
					</div>
					<div class="space-y-2">
						{#each config.members as member (member.username)}
							<div class="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-stone-200/70 bg-stone-50/60 px-3 py-2.5 dark:border-stone-800 dark:bg-stone-900/40">
								<p class="text-sm font-medium text-stone-900 dark:text-stone-100">
									{member.display_name}
									<span class="ml-1 text-xs font-normal text-stone-500">@{member.username}</span>
									{#if member.is_admin}
										<span class="ml-1.5 rounded-full bg-amber-100 px-2 py-0.5 text-[10px] font-semibold text-amber-900 dark:bg-amber-500/20 dark:text-amber-300">Admin</span>
									{/if}
								</p>
								<div class="flex flex-wrap items-center gap-1.5">
									{#each config.circles.filter((c) => c !== 'private') as c (c)}
										{@const active = member.circles.includes(c)}
										<button
											type="button"
											disabled={c === 'household'}
											onclick={() => toggleMemberCircle(member.username, member.display_name, member.circles, member.is_admin, c)}
											class="rounded-full border px-2.5 py-0.5 text-[11px] font-medium capitalize transition {active
												? 'border-amber-400 bg-amber-100/90 text-amber-950 dark:border-amber-500/40 dark:bg-amber-500/20 dark:text-amber-200'
												: 'border-stone-200 bg-white text-stone-400 dark:border-stone-700 dark:bg-stone-900'} disabled:opacity-70"
										>
											{c}
										</button>
									{/each}
									{#if member.display_name.toLowerCase() !== appState.currentUser.toLowerCase()}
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
					<form onsubmit={handleAddMember} class="grid gap-2 border-t border-stone-200/70 pt-3 sm:grid-cols-4 dark:border-stone-800">
						<input type="text" bind:value={newUsername} placeholder="Username" class="rounded-xl border border-stone-200 bg-stone-50 px-3 py-1.5 text-xs dark:border-stone-700 dark:bg-stone-900 dark:text-stone-100" />
						<input type="text" bind:value={newDisplayName} placeholder="Display name" class="rounded-xl border border-stone-200 bg-stone-50 px-3 py-1.5 text-xs dark:border-stone-700 dark:bg-stone-900 dark:text-stone-100" />
						<input type="text" bind:value={newCircles} placeholder="household, parents" class="rounded-xl border border-stone-200 bg-stone-50 px-3 py-1.5 text-xs dark:border-stone-700 dark:bg-stone-900 dark:text-stone-100" />
						<button type="submit" class="rounded-xl bg-amber-600 px-3 py-1.5 text-xs font-semibold text-white hover:bg-amber-700">Add Member</button>
					</form>
					<form onsubmit={handleAddCircle} class="flex gap-2 pt-1">
						<input type="text" bind:value={newCircleName} placeholder="New circle slug (e.g. kids, caregivers)" class="flex-1 rounded-xl border border-stone-200 bg-stone-50 px-3 py-1.5 text-xs dark:border-stone-700 dark:bg-stone-900 dark:text-stone-100" />
						<button type="submit" class="rounded-xl border border-stone-300 px-3 py-1.5 text-xs font-medium text-stone-700 hover:bg-stone-100 dark:border-stone-700 dark:text-stone-200">Add Circle</button>
					</form>
				</section>
			{/if}

			<!-- Privacy Shield Outbound LLM Masking Controls -->
			<PIIShieldSettingsCard />

			<!-- BYO AI Provider & Capability-Driven Model Routing -->
			<AIProviderSettingsCard />
		{/if}
	</div>
</div>
