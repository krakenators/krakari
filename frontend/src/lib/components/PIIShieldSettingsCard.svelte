<script lang="ts">
	import { Check, Loader2, RotateCcw, Save, ShieldCheck } from 'lucide-svelte';
	import { api } from '$lib/api/client';
	import type { PIIShieldConfig } from '$lib/api/types';
	import { appState } from '$lib/stores/user.svelte';

	let loading = $state(true);
	let saving = $state(false);
	let resetting = $state(false);
	let toast = $state<string | null>(null);
	let errorMsg = $state<string | null>(null);

	let config = $state<PIIShieldConfig | null>(null);
	let categories = $state<Record<string, boolean>>({});
	let customTermsText = $state('');

	function applyConfig(data: PIIShieldConfig) {
		config = data;
		categories = { ...data.categories };
		customTermsText = (data.custom_terms || []).join('\n');
	}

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
			const data = await api.getPiiShieldConfig();
			applyConfig(data);
		} catch (err) {
			errorMsg = err instanceof Error ? err.message : 'Failed to load PII Shield settings';
		} finally {
			loading = false;
		}
	}

	async function handleSave(e: Event) {
		e.preventDefault();
		if (!appState.isAdmin || saving) return;
		saving = true;
		errorMsg = null;
		try {
			const custom_terms = customTermsText
				.split('\n')
				.map((line) => line.trim())
				.filter((line) => line.length >= 3);
			const updated = await api.updatePiiShieldConfig({
				categories: { ...categories },
				custom_terms
			});
			applyConfig(updated);
			flash('PII Shield rules saved');
		} catch (err) {
			errorMsg = err instanceof Error ? err.message : 'Failed to save PII Shield settings';
		} finally {
			saving = false;
		}
	}

	async function handleReset() {
		if (!appState.isAdmin || resetting) return;
		resetting = true;
		errorMsg = null;
		try {
			const updated = await api.resetPiiShieldConfig();
			applyConfig(updated);
			flash('Reset to defaults');
		} catch (err) {
			errorMsg = err instanceof Error ? err.message : 'Failed to reset PII Shield settings';
		} finally {
			resetting = false;
		}
	}

	$effect(() => {
		if (!appState.configLoaded || !appState.isAdmin) return;
		void appState.currentUser;
		loadConfig();
	});
</script>

<section class="space-y-3 rounded-2xl border border-stone-200/80 bg-white p-4 shadow-2xs dark:border-stone-800 dark:bg-[#1d1d1b]">
	<div class="flex flex-wrap items-center justify-between gap-2">
		<div class="flex flex-wrap items-center gap-2">
			<ShieldCheck class="h-4 w-4 text-emerald-600 dark:text-emerald-400" />
			<h2 class="text-sm font-semibold text-stone-900 dark:text-stone-100">
				Privacy Shield (Outbound LLM Masking)
			</h2>
			{#if config}
				<span
					class="rounded-full px-2 py-0.5 text-[10px] font-semibold uppercase tracking-wide {config.enabled
						? 'bg-emerald-100 text-emerald-900 dark:bg-emerald-500/20 dark:text-emerald-300'
						: 'bg-stone-200 text-stone-600 dark:bg-stone-800 dark:text-stone-400'}"
				>
					{config.enabled ? config.privacy_policy.replace(/_/g, ' ') : 'Disabled'}
				</span>
			{/if}
		</div>
		{#if toast}
			<span class="inline-flex items-center gap-1 rounded-full bg-emerald-100 px-2.5 py-0.5 text-[11px] font-medium text-emerald-900 dark:bg-emerald-500/20 dark:text-emerald-300">
				<Check class="h-3 w-3" />
				{toast}
			</span>
		{/if}
	</div>

	<p class="text-xs text-stone-500 dark:text-stone-400">
		Choose which sensitive data categories are deterministically replaced with reversible tokens (e.g.
		<code class="rounded bg-stone-100 px-1 py-0.5 text-[11px] dark:bg-stone-800">[ADDR_1]</code>) before
		calling external LLMs and restored locally in your replies and saved records.
	</p>

	{#if errorMsg}
		<div class="rounded-xl border border-red-200 bg-red-50 px-3 py-2 text-xs text-red-800 dark:border-red-900/50 dark:bg-red-950/40 dark:text-red-300">
			{errorMsg}
		</div>
	{/if}

	{#if loading && !config}
		<div class="h-36 animate-pulse rounded-xl bg-stone-100 dark:bg-stone-800/60"></div>
	{:else if config}
		<form onsubmit={handleSave} class="space-y-3">
			<div class="grid gap-2 sm:grid-cols-2">
				{#each config.catalog as item (item.id)}
					<label
						class="flex cursor-pointer items-start gap-2.5 rounded-xl border p-3 transition {categories[item.id]
							? 'border-emerald-300/90 bg-emerald-50/40 dark:border-emerald-500/35 dark:bg-emerald-950/20'
							: 'border-stone-200/80 bg-stone-50/50 hover:bg-stone-100/60 dark:border-stone-800 dark:bg-stone-900/40 dark:hover:bg-stone-900/70'}"
					>
						<input
							type="checkbox"
							bind:checked={categories[item.id]}
							disabled={!appState.isAdmin}
							class="mt-0.5 rounded border-stone-300 text-emerald-600 focus:ring-emerald-500 dark:border-stone-600"
						/>
						<div class="min-w-0 flex-1 space-y-1">
							<div class="flex flex-wrap items-center gap-1.5">
								<span class="text-xs font-semibold text-stone-900 dark:text-stone-100">
									{item.label}
								</span>
								{#each item.tokens.slice(0, 3) as tok (tok)}
									<code class="rounded bg-stone-200/70 px-1 py-0.5 text-[10px] text-stone-700 dark:bg-stone-800 dark:text-stone-300">
										{tok}
									</code>
								{/each}
								{#if item.tokens.length > 3}
									<span class="text-[10px] text-stone-400">+{item.tokens.length - 3}</span>
								{/if}
							</div>
							<p class="text-[11px] leading-relaxed text-stone-500 dark:text-stone-400">
								{item.description}
							</p>
						</div>
					</label>
				{/each}
			</div>

			<label class="block space-y-1">
				<span class="text-xs font-medium text-stone-700 dark:text-stone-300">
					Custom Protected Terms (optional, one per line — encrypted at rest)
				</span>
				<textarea
					rows="3"
					bind:value={customTermsText}
					disabled={!appState.isAdmin}
					placeholder={"e.g.\n742 Evergreen Terrace\nGate Code 4829\nHome Wi-Fi Password"}
					class="w-full rounded-xl border border-stone-200 bg-stone-50/70 px-3 py-2 text-xs text-stone-900 focus:border-amber-400 focus:outline-none disabled:opacity-65 dark:border-stone-700 dark:bg-stone-900/70 dark:text-stone-100"
				></textarea>
				<span class="block text-[11px] text-stone-400 dark:text-stone-500">
					Exact case-insensitive phrases (3+ characters) replaced with <code class="font-mono">[SECRET_1]</code> before cloud LLM calls.
				</span>
			</label>

			{#if appState.isAdmin}
				<div class="flex flex-wrap items-center justify-between gap-2 pt-1">
					<button
						type="button"
						disabled={resetting || config.source === 'default'}
						onclick={handleReset}
						class="inline-flex items-center gap-1.5 rounded-xl border border-stone-200 px-3 py-1.5 text-xs font-medium text-stone-600 transition hover:bg-stone-100 disabled:opacity-45 dark:border-stone-700 dark:text-stone-300 dark:hover:bg-stone-800"
					>
						{#if resetting}
							<Loader2 class="h-3.5 w-3.5 animate-spin" />
						{:else}
							<RotateCcw class="h-3.5 w-3.5" />
						{/if}
						<span>Reset Defaults</span>
					</button>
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
						<span>Save Masking Rules</span>
					</button>
				</div>
			{/if}
		</form>
	{/if}
</section>
