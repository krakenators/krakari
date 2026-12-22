<script lang="ts">
	import { Check, ChevronDown, ChevronUp, Cpu, Eye, Globe, Loader2, RotateCcw, Sparkles, Wrench } from 'lucide-svelte';
	import { api } from '$lib/api/client';
	import { appState } from '$lib/stores/user.svelte';

	interface Capabilities {
		api_format: string;
		supports_vision: boolean;
		supports_json_mode: boolean;
		supports_tools: boolean;
		web_search_mode: string;
		max_images_per_call: number;
	}

	interface Preset {
		id: string;
		display_name: string;
		default_base_url: string;
		default_model: string;
		suggested_models: string[];
		requires_api_key: boolean;
		notes: string;
		capabilities: Capabilities;
	}

	let loading = $state(true);
	let saving = $state(false);
	let testing = $state(false);
	let showAdvanced = $state(false);
	let toast = $state<string | null>(null);
	let errorMsg = $state<string | null>(null);

	let presets = $state<Preset[]>([]);
	let source = $state<'database' | 'env'>('env');
	let hasApiKey = $state(false);
	let apiKeyHint = $state<string | null>(null);

	let provider = $state('gemini');
	let baseUrl = $state('');
	let apiKey = $state('');
	let model = $state('');
	let chatModel = $state('');
	let extractionModel = $state('');
	let visionModel = $state('');

	let selectedPreset = $derived(presets.find((p) => p.id === provider) ?? null);
	let activeCaps = $derived<Capabilities | null>(selectedPreset?.capabilities ?? null);

	function flash(msg: string) {
		toast = msg;
		setTimeout(() => {
			if (toast === msg) toast = null;
		}, 4000);
	}

	function applyConfigResponse(cfg: Awaited<ReturnType<typeof api.getAiConfig>>) {
		presets = cfg.presets;
		source = cfg.source;
		hasApiKey = cfg.has_api_key;
		apiKeyHint = cfg.api_key_hint;
		provider = cfg.provider;
		baseUrl = cfg.base_url;
		model = cfg.model;
		chatModel = cfg.chat_model !== cfg.model ? cfg.chat_model : '';
		extractionModel = cfg.extraction_model !== cfg.model ? cfg.extraction_model : '';
		visionModel = cfg.vision_model !== cfg.model ? cfg.vision_model : '';
		apiKey = '';
	}

	async function loadConfig() {
		loading = true;
		errorMsg = null;
		try {
			const cfg = await api.getAiConfig();
			applyConfigResponse(cfg);
		} catch (err) {
			errorMsg = err instanceof Error ? err.message : 'Failed to load AI provider settings';
		} finally {
			loading = false;
		}
	}

	$effect(() => {
		void appState.currentUser;
		loadConfig();
	});

	function handleProviderChange(nextId: string) {
		provider = nextId;
		const p = presets.find((item) => item.id === nextId);
		if (p) {
			baseUrl = p.default_base_url;
			model = p.default_model;
		}
	}

	async function handleSave(e: Event) {
		e.preventDefault();
		if (saving || !model.trim()) return;
		saving = true;
		errorMsg = null;
		try {
			await api.updateAiConfig({
				provider,
				base_url: baseUrl.trim() || undefined,
				api_key: apiKey.trim() || undefined,
				model: model.trim(),
				chat_model: chatModel.trim() || undefined,
				extraction_model: extractionModel.trim() || undefined,
				vision_model: visionModel.trim() || undefined
			});
			flash('AI provider configuration saved (active immediately)');
			await loadConfig();
		} catch (err) {
			errorMsg = err instanceof Error ? err.message : 'Failed to save AI provider config';
		} finally {
			saving = false;
		}
	}

	async function handleTest() {
		testing = true;
		errorMsg = null;
		try {
			const res = await api.testAiConfig({
				provider,
				base_url: baseUrl.trim() || undefined,
				api_key: apiKey.trim() || undefined,
				model: model.trim() || undefined
			});
			if (res.ok) {
				flash(`Connected to ${res.provider} (${res.model}) in ${res.latency_ms}ms`);
			} else {
				errorMsg = res.error || 'Connection test failed';
			}
		} catch (err) {
			errorMsg = err instanceof Error ? err.message : 'Connection test failed';
		} finally {
			testing = false;
		}
	}

	async function handleReset() {
		saving = true;
		errorMsg = null;
		try {
			await api.resetAiConfig();
			flash('Reverted AI provider to environment / OpenBao defaults');
			await loadConfig();
		} catch (err) {
			errorMsg = err instanceof Error ? err.message : 'Failed to reset AI config';
		} finally {
			saving = false;
		}
	}
</script>

<section class="rounded-2xl border border-stone-200/80 bg-white p-5 shadow-2xs dark:border-stone-800 dark:bg-[#1c1c1a]">
	<div class="mb-4 flex flex-wrap items-start justify-between gap-2">
		<div>
			<div class="flex flex-wrap items-center gap-2">
				<Cpu class="h-4 w-4 text-amber-600 dark:text-amber-400" />
				<h2 class="text-sm font-semibold text-stone-900 dark:text-stone-100">
					AI Provider &amp; Model Routing
				</h2>
				<span class="rounded-full bg-stone-100 px-2 py-0.5 text-[10px] font-medium text-stone-600 dark:bg-stone-800 dark:text-stone-300">
					{source === 'database' ? 'Custom UI Override' : 'Env / OpenBao Default'}
				</span>
			</div>
			<p class="mt-0.5 text-xs text-stone-500 dark:text-stone-400">
				Bring your own API key (Gemini, Claude, OpenAI, DeepSeek, OpenRouter, or local Ollama) with automatic capability routing.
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
		<form onsubmit={handleSave} class="space-y-3.5">
			<div class="grid gap-3 sm:grid-cols-2">
				<label class="space-y-1 text-xs">
					<span class="font-medium text-stone-700 dark:text-stone-300">Provider</span>
					<select
						value={provider}
						onchange={(e) => handleProviderChange((e.currentTarget as HTMLSelectElement).value)}
						class="w-full rounded-xl border border-stone-200 bg-stone-50 px-3 py-2 text-xs text-stone-900 outline-none focus:border-amber-500 dark:border-stone-700 dark:bg-stone-900 dark:text-stone-100"
					>
						{#each presets as p (p.id)}
							<option value={p.id}>{p.display_name}</option>
						{/each}
					</select>
				</label>

				<label class="space-y-1 text-xs">
					<span class="font-medium text-stone-700 dark:text-stone-300">Primary Model</span>
					<input
						type="text"
						bind:value={model}
						list="ai-suggested-models"
						required
						placeholder="e.g. gemini-3.5-flash, claude-sonnet-4-20250514"
						class="w-full rounded-xl border border-stone-200 bg-stone-50 px-3 py-2 text-xs text-stone-900 outline-none focus:border-amber-500 dark:border-stone-700 dark:bg-stone-900 dark:text-stone-100"
					/>
					<datalist id="ai-suggested-models">
						{#each selectedPreset?.suggested_models ?? [] as m (m)}
							<option value={m}></option>
						{/each}
					</datalist>
				</label>

				<label class="space-y-1 text-xs">
					<span class="font-medium text-stone-700 dark:text-stone-300">API Base URL</span>
					<input
						type="url"
						bind:value={baseUrl}
						required
						class="w-full rounded-xl border border-stone-200 bg-stone-50 px-3 py-2 font-mono text-[11px] text-stone-900 outline-none focus:border-amber-500 dark:border-stone-700 dark:bg-stone-900 dark:text-stone-100"
					/>
				</label>

				<label class="space-y-1 text-xs">
					<span class="font-medium text-stone-700 dark:text-stone-300">
						API Key {#if hasApiKey && apiKeyHint}<span class="font-normal text-stone-400">({apiKeyHint} saved)</span>{/if}
					</span>
					<input
						type="password"
						bind:value={apiKey}
						autocomplete="off"
						placeholder={hasApiKey ? 'Leave blank to keep saved key' : 'Paste API key (stored encrypted)'}
						class="w-full rounded-xl border border-stone-200 bg-stone-50 px-3 py-2 text-xs text-stone-900 outline-none focus:border-amber-500 dark:border-stone-700 dark:bg-stone-900 dark:text-stone-100"
					/>
				</label>
			</div>

			{#if activeCaps}
				<div class="flex flex-wrap items-center gap-1.5">
					<span class="inline-flex items-center gap-1 rounded-full px-2 py-0.5 text-[10px] font-medium {activeCaps.supports_vision ? 'bg-emerald-100 text-emerald-800 dark:bg-emerald-500/20 dark:text-emerald-300' : 'bg-stone-100 text-stone-500 dark:bg-stone-800 dark:text-stone-400'}">
						<Eye class="h-3 w-3" />
						{activeCaps.supports_vision ? `Vision (${activeCaps.max_images_per_call} imgs/call)` : 'Text-only'}
					</span>
					<span class="inline-flex items-center gap-1 rounded-full px-2 py-0.5 text-[10px] font-medium {activeCaps.supports_tools ? 'bg-emerald-100 text-emerald-800 dark:bg-emerald-500/20 dark:text-emerald-300' : 'bg-stone-100 text-stone-500 dark:bg-stone-800 dark:text-stone-400'}">
						<Wrench class="h-3 w-3" />
						Tool Calling
					</span>
					<span class="inline-flex items-center gap-1 rounded-full px-2 py-0.5 text-[10px] font-medium {activeCaps.web_search_mode !== 'none' ? 'bg-sky-100 text-sky-900 dark:bg-sky-500/20 dark:text-sky-300' : 'bg-stone-100 text-stone-500 dark:bg-stone-800 dark:text-stone-400'}">
						<Globe class="h-3 w-3" />
						{activeCaps.web_search_mode === 'gemini_grounding' ? 'Native Web Search Grounding' : 'No Native Web Search'}
					</span>
				</div>
			{/if}

			{#if selectedPreset?.notes}
				<p class="text-[11px] text-stone-500 dark:text-stone-400">{selectedPreset.notes}</p>
			{/if}

			<div>
				<button
					type="button"
					onclick={() => (showAdvanced = !showAdvanced)}
					class="inline-flex items-center gap-1 text-xs font-medium text-amber-700 hover:underline dark:text-amber-400"
				>
					<span>Per-Task Model Overrides (optional)</span>
					{#if showAdvanced}
						<ChevronUp class="h-3.5 w-3.5" />
					{:else}
						<ChevronDown class="h-3.5 w-3.5" />
					{/if}
				</button>

				{#if showAdvanced}
					<div class="mt-2.5 grid gap-2.5 rounded-xl border border-stone-200/80 bg-stone-50/70 p-3 sm:grid-cols-3 dark:border-stone-800 dark:bg-stone-900/50">
						<label class="space-y-1 text-xs">
							<span class="font-medium text-stone-700 dark:text-stone-300">Chat Model</span>
							<input
								type="text"
								bind:value={chatModel}
								placeholder={`Default (${model || 'primary'})`}
								class="w-full rounded-lg border border-stone-200 bg-white px-2.5 py-1.5 text-xs dark:border-stone-700 dark:bg-stone-900 dark:text-stone-100"
							/>
						</label>
						<label class="space-y-1 text-xs">
							<span class="font-medium text-stone-700 dark:text-stone-300">Extraction / Deals Model</span>
							<input
								type="text"
								bind:value={extractionModel}
								placeholder={`Default (${model || 'primary'})`}
								class="w-full rounded-lg border border-stone-200 bg-white px-2.5 py-1.5 text-xs dark:border-stone-700 dark:bg-stone-900 dark:text-stone-100"
							/>
						</label>
						<label class="space-y-1 text-xs">
							<span class="font-medium text-stone-700 dark:text-stone-300">Vision / OCR Model</span>
							<input
								type="text"
								bind:value={visionModel}
								placeholder={`Default (${model || 'primary'})`}
								class="w-full rounded-lg border border-stone-200 bg-white px-2.5 py-1.5 text-xs dark:border-stone-700 dark:bg-stone-900 dark:text-stone-100"
							/>
						</label>
					</div>
				{/if}
			</div>

			<div class="flex flex-wrap items-center justify-between gap-2 pt-1">
				<div class="flex items-center gap-2">
					<button
						type="button"
						disabled={testing}
						onclick={handleTest}
						class="inline-flex items-center gap-1.5 rounded-xl border border-stone-200 bg-white px-3 py-1.5 text-xs font-medium text-stone-700 transition hover:bg-stone-100 disabled:opacity-50 dark:border-stone-700 dark:bg-stone-900 dark:text-stone-200"
					>
						{#if testing}
							<Loader2 class="h-3.5 w-3.5 animate-spin" />
							<span>Testing…</span>
						{:else}
							<Sparkles class="h-3.5 w-3.5 text-amber-600 dark:text-amber-400" />
							<span>Test Connection</span>
						{/if}
					</button>
					{#if source === 'database'}
						<button
							type="button"
							disabled={saving}
							onclick={handleReset}
							class="inline-flex items-center gap-1 rounded-xl border border-stone-200 px-3 py-1.5 text-xs font-medium text-stone-600 hover:bg-stone-100 dark:border-stone-700 dark:text-stone-300"
						>
							<RotateCcw class="h-3.5 w-3.5" />
							<span>Reset to Env Default</span>
						</button>
					{/if}
				</div>

				<button
					type="submit"
					disabled={saving || !model.trim()}
					class="inline-flex items-center gap-1.5 rounded-xl bg-stone-900 px-4 py-1.5 text-xs font-medium text-white transition hover:bg-stone-800 disabled:opacity-50 dark:bg-amber-500 dark:text-stone-950 dark:hover:bg-amber-400"
				>
					{#if saving}
						<Loader2 class="h-3.5 w-3.5 animate-spin" />
						<span>Saving…</span>
					{:else}
						<Check class="h-3.5 w-3.5" />
						<span>Save AI Config</span>
					{/if}
				</button>
			</div>
		</form>
	{/if}
</section>
