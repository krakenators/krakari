<script lang="ts">
	import { AlertTriangle, X } from 'lucide-svelte';
	import { confirmDialog } from '$lib/stores/confirm.svelte';

	function handleKeydown(e: KeyboardEvent) {
		if (confirmDialog.open && e.key === 'Escape') {
			e.preventDefault();
			confirmDialog.resolve(false);
		}
	}
</script>

<svelte:window onkeydown={handleKeydown} />

{#if confirmDialog.open && confirmDialog.options}
	{@const opts = confirmDialog.options}
	<div
		role="dialog"
		aria-modal="true"
		aria-labelledby="confirm-dialog-title"
		class="fixed inset-0 z-[80] flex items-center justify-center p-4"
	>
		<button
			type="button"
			aria-label="Close confirmation dialog"
			onclick={() => confirmDialog.resolve(false)}
			class="fixed inset-0 bg-stone-950/50 backdrop-blur-[2px]"
		></button>
		<div
			class="relative z-10 w-full max-w-sm rounded-2xl border border-stone-200 bg-white p-5 shadow-2xl dark:border-stone-700 dark:bg-[#1e1e1c]"
		>
			<div class="flex items-start justify-between gap-3">
				<div class="flex items-center gap-2.5">
					{#if opts.destructive}
						<span
							class="flex h-9 w-9 shrink-0 items-center justify-center rounded-xl bg-red-100 text-red-700 dark:bg-red-950/60 dark:text-red-400"
						>
							<AlertTriangle class="h-4.5 w-4.5" />
						</span>
					{/if}
					<h2
						id="confirm-dialog-title"
						class="text-base font-semibold text-stone-900 dark:text-stone-100"
					>
						{opts.title}
					</h2>
				</div>
				<button
					type="button"
					onclick={() => confirmDialog.resolve(false)}
					aria-label="Cancel"
					class="rounded-lg p-1 text-stone-400 hover:bg-stone-100 hover:text-stone-700 dark:hover:bg-stone-800 dark:hover:text-stone-200"
				>
					<X class="h-4 w-4" />
				</button>
			</div>

			<p class="mt-2.5 text-sm leading-relaxed text-stone-600 dark:text-stone-300">
				{opts.message}
			</p>

			<div class="mt-5 flex justify-end gap-2">
				<button
					type="button"
					onclick={() => confirmDialog.resolve(false)}
					class="rounded-xl border border-stone-300 bg-white px-3.5 py-2 text-xs font-medium text-stone-700 transition hover:bg-stone-100 dark:border-stone-700 dark:bg-stone-900 dark:text-stone-200 dark:hover:bg-stone-800"
				>
					{opts.cancelLabel || 'Cancel'}
				</button>
				<button
					type="button"
					onclick={() => confirmDialog.resolve(true)}
					class="rounded-xl px-3.5 py-2 text-xs font-semibold text-white shadow-xs transition {opts.destructive
						? 'bg-red-600 hover:bg-red-700 dark:bg-red-600 dark:hover:bg-red-500'
						: 'bg-stone-900 hover:bg-stone-800 dark:bg-amber-600 dark:text-stone-950 dark:hover:bg-amber-500'}"
				>
					{opts.confirmLabel || 'Confirm'}
				</button>
			</div>
		</div>
	</div>
{/if}
