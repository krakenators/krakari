<script lang="ts">
	import ListsPanel from '$lib/components/ListsPanel.svelte';
</script>

<div class="h-full overflow-y-auto px-4 pt-5 pb-28 sm:px-8 sm:pt-7">
	<div class="mx-auto max-w-5xl space-y-5">
		<div>
			<h1 class="text-2xl font-semibold tracking-tight text-stone-900 dark:text-stone-50">
				Lists
			</h1>
			<p class="mt-0.5 text-sm text-stone-500 dark:text-stone-400">
				Shared shopping, packing &amp; household lists with automatic aisle grouping and live store deals.
			</p>
		</div>

		<ListsPanel />
	</div>
</div>
