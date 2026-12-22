<script lang="ts">
	import { AlertCircle, CheckCircle2, Info, X } from 'lucide-svelte';
	import { toastStore } from '$lib/stores/toast.svelte';
</script>

{#if toastStore.items.length > 0}
	<div
		aria-live="polite"
		class="pointer-events-none fixed right-4 bottom-20 z-[70] flex max-w-sm flex-col gap-2 md:bottom-5"
	>
		{#each toastStore.items as item (item.id)}
			<div
				class="pointer-events-auto flex items-center gap-2.5 rounded-2xl border px-3.5 py-2.5 text-xs font-medium shadow-lg backdrop-blur-md {item.kind === 'success'
					? 'border-emerald-300/90 bg-emerald-50/95 text-emerald-950 dark:border-emerald-700/60 dark:bg-emerald-950/90 dark:text-emerald-200'
					: item.kind === 'error'
						? 'border-red-300/90 bg-red-50/95 text-red-950 dark:border-red-800/60 dark:bg-red-950/90 dark:text-red-200'
						: 'border-stone-200/90 bg-white/95 text-stone-900 dark:border-stone-700 dark:bg-stone-900/95 dark:text-stone-100'}"
			>
				{#if item.kind === 'success'}
					<CheckCircle2 class="h-4 w-4 shrink-0 text-emerald-600 dark:text-emerald-400" />
				{:else if item.kind === 'error'}
					<AlertCircle class="h-4 w-4 shrink-0 text-red-600 dark:text-red-400" />
				{:else}
					<Info class="h-4 w-4 shrink-0 text-amber-600 dark:text-amber-400" />
				{/if}
				<span class="min-w-0 flex-1">{item.message}</span>
				{#if item.action}
					<a
						href={item.action.href}
						onclick={() => toastStore.dismiss(item.id)}
						class="shrink-0 underline underline-offset-2 opacity-90 hover:opacity-100"
					>
						{item.action.label}
					</a>
				{/if}
				<button
					type="button"
					onclick={() => toastStore.dismiss(item.id)}
					aria-label="Dismiss notification"
					class="shrink-0 rounded-md p-0.5 opacity-60 hover:opacity-100"
				>
					<X class="h-3.5 w-3.5" />
				</button>
			</div>
		{/each}
	</div>
{/if}
