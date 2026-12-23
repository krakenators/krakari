<script lang="ts">
	import { Check, Home, Loader2, Save } from 'lucide-svelte';
	import { api } from '$lib/api/client';
	import type { HouseholdProfile } from '$lib/api/types';
	import { appState } from '$lib/stores/user.svelte';

	let loading = $state(true);
	let saving = $state(false);
	let toast = $state<string | null>(null);
	let errorMsg = $state<string | null>(null);

	let householdName = $state('Krakari');
	let aiInstructions = $state('');
	let shoppingListsCsv = $state('Groceries, Costco');
	let pantryLocationsCsv = $state('fridge, freezer, pantry, backstock');

	function applyProfile(profile: HouseholdProfile) {
		householdName = profile.household_name || 'Krakari';
		aiInstructions = profile.ai_instructions || '';
		shoppingListsCsv = (profile.default_shopping_lists || []).join(', ');
		pantryLocationsCsv = (profile.pantry_locations || []).join(', ');
	}

	function flash(msg: string) {
		toast = msg;
		setTimeout(() => {
			if (toast === msg) toast = null;
		}, 2800);
	}

	async function loadProfile() {
		loading = true;
		errorMsg = null;
		try {
			const profile = await api.getHouseholdProfile();
			applyProfile(profile);
		} catch (err) {
			errorMsg = err instanceof Error ? err.message : 'Failed to load household profile';
		} finally {
			loading = false;
		}
	}

	async function handleSave(e: Event) {
		e.preventDefault();
		if (!appState.isAdmin) return;
		saving = true;
		errorMsg = null;
		try {
			const default_shopping_lists = shoppingListsCsv
				.split(',')
				.map((s) => s.trim())
				.filter(Boolean);
			const pantry_locations = pantryLocationsCsv
				.split(',')
				.map((s) => s.trim().toLowerCase())
				.filter(Boolean);
			const updated = await api.updateHouseholdProfile({
				household_name: householdName.trim() || 'Krakari',
				ai_instructions: aiInstructions.trim(),
				default_shopping_lists,
				pantry_locations
			});
			applyProfile(updated);
			flash('Household profile saved');
		} catch (err) {
			errorMsg = err instanceof Error ? err.message : 'Failed to save household profile';
		} finally {
			saving = false;
		}
	}

	$effect(() => {
		void appState.currentUser;
		loadProfile();
	});
</script>

<section class="space-y-3 rounded-2xl border border-stone-200/80 bg-white p-4 shadow-2xs dark:border-stone-800 dark:bg-[#1d1d1b]">
	<div class="flex flex-wrap items-center justify-between gap-2">
		<div class="flex items-center gap-2">
			<Home class="h-4 w-4 text-amber-600 dark:text-amber-400" />
			<h2 class="text-sm font-semibold text-stone-900 dark:text-stone-100">Household Profile &amp; AI Preferences</h2>
		</div>
		{#if toast}
			<span class="inline-flex items-center gap-1 rounded-full bg-emerald-100 px-2.5 py-0.5 text-[11px] font-medium text-emerald-900 dark:bg-emerald-500/20 dark:text-emerald-300">
				<Check class="h-3 w-3" />
				{toast}
			</span>
		{/if}
	</div>

	<p class="text-xs text-stone-500 dark:text-stone-400">
		Customize household-wide AI guidance (units, dietary notes, tone) and default Kitchen lists &amp; pantry locations without editing environment variables.
	</p>

	{#if errorMsg}
		<div class="rounded-xl border border-red-200 bg-red-50 px-3 py-2 text-xs text-red-800 dark:border-red-900/50 dark:bg-red-950/40 dark:text-red-300">
			{errorMsg}
		</div>
	{/if}

	{#if loading}
		<div class="h-28 animate-pulse rounded-xl bg-stone-100 dark:bg-stone-800/60"></div>
	{:else}
		<form onsubmit={handleSave} class="space-y-3">
			<div class="grid gap-3 sm:grid-cols-2">
				<label class="block space-y-1">
					<span class="text-xs font-medium text-stone-700 dark:text-stone-300">Household Name</span>
					<input
						type="text"
						bind:value={householdName}
						disabled={!appState.isAdmin}
						maxlength="80"
						placeholder="Krakari"
						class="w-full rounded-xl border border-stone-200 bg-stone-50/70 px-3 py-2 text-xs text-stone-900 focus:border-amber-400 focus:outline-none disabled:opacity-65 dark:border-stone-700 dark:bg-stone-900/70 dark:text-stone-100"
					/>
				</label>

				<label class="block space-y-1">
					<span class="text-xs font-medium text-stone-700 dark:text-stone-300">Default Shopping Lists</span>
					<input
						type="text"
						bind:value={shoppingListsCsv}
						disabled={!appState.isAdmin}
						placeholder="Groceries, Costco, Target"
						class="w-full rounded-xl border border-stone-200 bg-stone-50/70 px-3 py-2 text-xs text-stone-900 focus:border-amber-400 focus:outline-none disabled:opacity-65 dark:border-stone-700 dark:bg-stone-900/70 dark:text-stone-100"
					/>
				</label>
			</div>

			<label class="block space-y-1">
				<span class="text-xs font-medium text-stone-700 dark:text-stone-300">Pantry Storage Locations</span>
				<input
					type="text"
					bind:value={pantryLocationsCsv}
					disabled={!appState.isAdmin}
					placeholder="fridge, freezer, pantry, backstock"
					class="w-full rounded-xl border border-stone-200 bg-stone-50/70 px-3 py-2 text-xs text-stone-900 focus:border-amber-400 focus:outline-none disabled:opacity-65 dark:border-stone-700 dark:bg-stone-900/70 dark:text-stone-100"
				/>
			</label>

			<label class="block space-y-1">
				<span class="text-xs font-medium text-stone-700 dark:text-stone-300">AI Household Instructions</span>
				<textarea
					rows="3"
					bind:value={aiInstructions}
					disabled={!appState.isAdmin}
					maxlength="2000"
					placeholder="e.g., Prefer US customary units, avoid peanuts in meal plans, keep answers concise with bullet points."
					class="w-full rounded-xl border border-stone-200 bg-stone-50/70 px-3 py-2 text-xs text-stone-900 focus:border-amber-400 focus:outline-none disabled:opacity-65 dark:border-stone-700 dark:bg-stone-900/70 dark:text-stone-100"
				></textarea>
			</label>

			{#if appState.isAdmin}
				<div class="flex justify-end">
					<button
						type="submit"
						disabled={saving}
						class="inline-flex items-center gap-1.5 rounded-xl bg-amber-600 px-3.5 py-1.5 text-xs font-semibold text-white transition hover:bg-amber-700 disabled:opacity-60"
					>
						{#if saving}
							<Loader2 class="h-3.5 w-3.5 animate-spin" />
						{:else}
							<Save class="h-3.5 w-3.5" />
						{/if}
						<span>Save Profile</span>
					</button>
				</div>
			{:else}
				<p class="text-[11px] text-stone-500 dark:text-stone-400">
					Only household admins can modify household profile settings.
				</p>
			{/if}
		</form>
	{/if}
</section>
