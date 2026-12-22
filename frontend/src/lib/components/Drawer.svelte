<script lang="ts">
	import type { Snippet } from 'svelte';
	import { X } from 'lucide-svelte';

	let {
		open = false,
		title = '',
		onClose,
		maxWidthClass = 'max-w-xl',
		children
	}: {
		open: boolean;
		title?: string;
		onClose: () => void;
		maxWidthClass?: string;
		children: Snippet;
	} = $props();

	function handleKeydown(e: KeyboardEvent) {
		if (open && e.key === 'Escape') {
			e.preventDefault();
			onClose();
		}
	}
</script>

<svelte:window onkeydown={handleKeydown} />

{#if open}
	<div
		role="dialog"
		aria-modal="true"
		aria-label={title || 'Drawer'}
		class="fixed inset-0 z-50 flex justify-end bg-stone-950/40 backdrop-blur-[1px]"
	>
		<button
			type="button"
			aria-label="Close panel"
			onclick={onClose}
			class="flex-1 cursor-default"
		></button>
		<div
			class="flex h-full w-full {maxWidthClass} flex-col border-l border-stone-200 bg-[#faf8f5] shadow-2xl dark:border-stone-800 dark:bg-[#181816]"
		>
			{#if title}
				<div
					class="flex items-center justify-between border-b border-stone-200 px-5 py-3.5 dark:border-stone-800"
				>
					<h2 class="truncate text-base font-semibold text-stone-900 dark:text-stone-100">
						{title}
					</h2>
					<button
						type="button"
						onclick={onClose}
						aria-label="Close"
						class="rounded-lg p-1.5 text-stone-500 hover:bg-stone-200 dark:text-stone-400 dark:hover:bg-stone-800"
					>
						<X class="h-4 w-4" />
					</button>
				</div>
			{/if}
			{@render children()}
		</div>
	</div>
{/if}
