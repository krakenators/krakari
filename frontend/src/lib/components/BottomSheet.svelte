<script lang="ts">
	import type { Snippet } from 'svelte';
	import { X } from 'lucide-svelte';

	let {
		open = false,
		title = '',
		subtitle = '',
		maxHeightClass = 'max-h-[85dvh]',
		onClose,
		headerActions,
		children
	}: {
		open: boolean;
		title?: string;
		subtitle?: string;
		maxHeightClass?: string;
		onClose: () => void;
		headerActions?: Snippet;
		children: Snippet;
	} = $props();

	function handleKeydown(e: KeyboardEvent) {
		if (open && e.key === 'Escape') {
			onClose();
		}
	}
</script>

<svelte:window onkeydown={handleKeydown} />

{#if open}
	<div
		role="dialog"
		aria-modal="true"
		aria-label={title || 'Detail sheet'}
		class="fixed inset-0 z-50 flex items-end justify-center md:items-center md:p-4"
	>
		<!-- Backdrop -->
		<button
			type="button"
			aria-label="Close sheet"
			onclick={onClose}
			class="fixed inset-0 bg-stone-950/45 backdrop-blur-[2px] transition-opacity"
		></button>

		<!-- Sheet Container (Mobile Bottom Sheet -> Desktop Centered Modal) -->
		<div
			class="pb-safe relative z-10 flex w-full flex-col overflow-hidden rounded-t-3xl border-t border-stone-200 bg-[#faf8f5] shadow-2xl md:max-w-2xl md:rounded-3xl md:border dark:border-stone-700/90 dark:bg-[#1a1a18] {maxHeightClass}"
		>
			<!-- Drag Handle (mobile) -->
			<div class="flex shrink-0 justify-center pt-2.5 pb-1 md:hidden">
				<div class="h-1 w-10 rounded-full bg-stone-300 dark:bg-stone-600"></div>
			</div>

			<!-- Header -->
			{#if title || headerActions}
				<div
					class="flex shrink-0 items-center justify-between gap-3 border-b border-stone-200/80 px-4 py-2.5 md:px-5 md:py-3.5 dark:border-stone-800"
				>
					<div class="min-w-0">
						{#if title}
							<h2 class="truncate text-base font-semibold text-stone-900 dark:text-stone-100">
								{title}
							</h2>
						{/if}
						{#if subtitle}
							<p class="truncate text-xs text-stone-500 dark:text-stone-400">
								{subtitle}
							</p>
						{/if}
					</div>
					<div class="flex shrink-0 items-center gap-1.5">
						{#if headerActions}
							{@render headerActions()}
						{/if}
						<button
							type="button"
							onclick={onClose}
							aria-label="Close"
							class="rounded-full p-1.5 text-stone-500 transition hover:bg-stone-200/70 hover:text-stone-900 dark:text-stone-400 dark:hover:bg-stone-800 dark:hover:text-stone-100"
						>
							<X class="h-4 w-4" />
						</button>
					</div>
				</div>
			{/if}

			<!-- Scrollable Body -->
			<div class="min-h-0 flex-1 overflow-y-auto px-4 py-3.5 md:px-5 md:py-4">
				{@render children()}
			</div>
		</div>
	</div>
{/if}
