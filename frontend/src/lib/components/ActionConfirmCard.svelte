<script lang="ts">
	import {
		AlertTriangle,
		Check,
		CheckCircle2,
		ChevronDown,
		ChevronUp,
		Loader2,
		PlugZap,
		ShieldCheck,
		X,
		XCircle
	} from 'lucide-svelte';
	import { api } from '$lib/api/client';
	import type { MCPPendingAction } from '$lib/api/types';

	let { action: initialAction }: { action: MCPPendingAction } = $props();

	let override = $state<MCPPendingAction | null>(null);
	let current = $derived(override ?? initialAction);
	let busy = $state<'approve' | 'cancel' | null>(null);
	let localError = $state<string | null>(null);
	let showResult = $state(false);

	$effect(() => {
		void initialAction.id;
		void initialAction.status;
		override = null;
	});

	let argEntries = $derived(
		Object.entries(current.arguments || {}).filter(
			([, v]) => v !== null && v !== undefined && v !== ''
		)
	);

	function formatValue(val: unknown): string {
		if (Array.isArray(val)) return val.map((x) => String(x)).join(', ');
		if (typeof val === 'object' && val !== null) return JSON.stringify(val);
		return String(val);
	}

	async function handleApprove() {
		if (busy || current.status !== 'pending') return;
		busy = 'approve';
		localError = null;
		try {
			override = await api.approveMcpAction(current.id);
		} catch (err) {
			localError = err instanceof Error ? err.message : 'Failed to approve action';
		} finally {
			busy = null;
		}
	}

	async function handleCancel() {
		if (busy || current.status !== 'pending') return;
		busy = 'cancel';
		localError = null;
		try {
			override = await api.cancelMcpAction(current.id);
		} catch (err) {
			localError = err instanceof Error ? err.message : 'Failed to cancel action';
		} finally {
			busy = null;
		}
	}

	let resultText = $derived.by(() => {
		const res = current.result_payload;
		if (!res) return '';
		if (typeof res.text === 'string' && res.text.trim()) return res.text.trim();
		if (res.data) return JSON.stringify(res.data, null, 2);
		return JSON.stringify(res, null, 2);
	});
</script>

<div
	class="rounded-2xl border p-3.5 shadow-2xs transition {current.status === 'pending'
		? 'border-amber-300/90 bg-amber-50/70 dark:border-amber-500/40 dark:bg-amber-950/20'
		: current.status === 'executed'
			? 'border-emerald-200/90 bg-emerald-50/50 dark:border-emerald-500/30 dark:bg-emerald-950/15'
			: current.status === 'failed'
				? 'border-red-200/90 bg-red-50/50 dark:border-red-500/30 dark:bg-red-950/15'
				: 'border-stone-200/90 bg-stone-50/70 dark:border-stone-800 dark:bg-stone-900/50'}"
>
	<div class="flex flex-wrap items-start justify-between gap-2">
		<div class="min-w-0 space-y-0.5">
			<div class="flex flex-wrap items-center gap-1.5">
				<span
					class="inline-flex items-center gap-1 rounded-full bg-stone-900/10 px-2 py-0.5 text-[10px] font-semibold tracking-wide text-stone-700 uppercase dark:bg-white/10 dark:text-stone-300"
				>
					<PlugZap class="h-3 w-3 text-amber-700 dark:text-amber-400" />
					<span>{current.server_label || current.server_name}</span>
				</span>
				<code class="text-[11px] text-stone-500 dark:text-stone-400">{current.tool_name}</code>
			</div>
			<p class="text-sm font-semibold text-stone-900 dark:text-stone-100">
				{current.summary}
			</p>
		</div>

		{#if current.status === 'pending'}
			<span
				class="inline-flex shrink-0 items-center gap-1 rounded-full bg-amber-200/80 px-2.5 py-0.5 text-[11px] font-medium text-amber-950 dark:bg-amber-500/25 dark:text-amber-200"
			>
				<ShieldCheck class="h-3.5 w-3.5" />
				<span>Awaiting approval</span>
			</span>
		{:else if current.status === 'executed'}
			<span
				class="inline-flex shrink-0 items-center gap-1 rounded-full bg-emerald-200/80 px-2.5 py-0.5 text-[11px] font-medium text-emerald-950 dark:bg-emerald-500/25 dark:text-emerald-200"
			>
				<CheckCircle2 class="h-3.5 w-3.5" />
				<span>Executed</span>
			</span>
		{:else if current.status === 'cancelled'}
			<span
				class="inline-flex shrink-0 items-center gap-1 rounded-full bg-stone-200 px-2.5 py-0.5 text-[11px] font-medium text-stone-700 dark:bg-stone-800 dark:text-stone-300"
			>
				<XCircle class="h-3.5 w-3.5" />
				<span>Cancelled</span>
			</span>
		{:else}
			<span
				class="inline-flex shrink-0 items-center gap-1 rounded-full bg-red-200/80 px-2.5 py-0.5 text-[11px] font-medium text-red-900 dark:bg-red-500/25 dark:text-red-200"
			>
				<AlertTriangle class="h-3.5 w-3.5" />
				<span class="capitalize">{current.status}</span>
			</span>
		{/if}
	</div>

	{#if argEntries.length > 0}
		<dl
			class="mt-2.5 grid gap-x-4 gap-y-1 rounded-xl border border-stone-200/70 bg-white/80 px-3 py-2 text-xs sm:grid-cols-2 dark:border-stone-800 dark:bg-stone-900/60"
		>
			{#each argEntries as [key, val] (key)}
				<div class="min-w-0">
					<dt class="text-[10px] font-semibold tracking-wide text-stone-400 uppercase">
						{key.replace(/_/g, ' ')}
					</dt>
					<dd class="break-words text-stone-800 dark:text-stone-200">{formatValue(val)}</dd>
				</div>
			{/each}
		</dl>
	{/if}

	{#if localError || current.error_message}
		<p class="mt-2 rounded-lg bg-red-100/80 px-2.5 py-1.5 text-xs text-red-900 dark:bg-red-950/60 dark:text-red-200">
			{localError || current.error_message}
		</p>
	{/if}

	{#if current.status === 'pending'}
		<div class="mt-3 flex flex-wrap items-center gap-2">
			<button
				type="button"
				disabled={busy !== null}
				onclick={handleApprove}
				class="inline-flex items-center gap-1.5 rounded-xl bg-stone-900 px-3.5 py-1.5 text-xs font-medium text-white shadow-2xs transition hover:bg-stone-800 active:scale-[0.99] disabled:opacity-60 dark:bg-amber-500 dark:text-stone-950 dark:hover:bg-amber-400"
			>
				{#if busy === 'approve'}
					<Loader2 class="h-3.5 w-3.5 animate-spin" />
					<span>Running…</span>
				{:else}
					<Check class="h-3.5 w-3.5" />
					<span>Approve &amp; Run</span>
				{/if}
			</button>
			<button
				type="button"
				disabled={busy !== null}
				onclick={handleCancel}
				class="inline-flex items-center gap-1.5 rounded-xl border border-stone-300 bg-white px-3 py-1.5 text-xs font-medium text-stone-700 transition hover:bg-stone-100 disabled:opacity-60 dark:border-stone-700 dark:bg-stone-900 dark:text-stone-300 dark:hover:bg-stone-800"
			>
				{#if busy === 'cancel'}
					<Loader2 class="h-3.5 w-3.5 animate-spin" />
				{:else}
					<X class="h-3.5 w-3.5" />
				{/if}
				<span>Cancel</span>
			</button>
		</div>
	{:else if current.status === 'executed' && resultText}
		<div class="mt-2">
			<button
				type="button"
				onclick={() => (showResult = !showResult)}
				class="inline-flex items-center gap-1 text-[11px] font-medium text-emerald-800 hover:underline dark:text-emerald-300"
			>
				<span>{showResult ? 'Hide result' : 'View result'}</span>
				{#if showResult}
					<ChevronUp class="h-3 w-3" />
				{:else}
					<ChevronDown class="h-3 w-3" />
				{/if}
			</button>
			{#if showResult}
				<pre
					class="mt-1.5 max-h-48 overflow-auto rounded-xl border border-emerald-200/70 bg-white/80 p-2.5 text-[11px] whitespace-pre-wrap text-stone-700 dark:border-emerald-900/50 dark:bg-stone-950/70 dark:text-stone-300"
				>{resultText}</pre>
			{/if}
		</div>
	{/if}
</div>
